/**
 * The four statuses of an order in a US store that buys by itself, as the owner wants them (2027-01-01).
 * The server works it out the same way for the Excel in ``backend/listings/us_order_status.py``: change both.
 */
export const US_STATUS_LABELS = { ready: 'Ready to buy', purchased: 'Purchased', completed: 'Completed', attention: 'Needs attention' };

const SHIPPED = ['sent', 'shipping_submitted', 'shipping_complete'];
const UPLOADED = ['manual', 'verified', 'already'];
const UPLOAD_FAILED = ['failed', 'not_verified'];

/** An order that Fetch added before the customer paid. It cannot be checked or bought. */
const notPaid = (o) => o.status === 'new' && o.raw_response_json?.source === 'order_file';

/**
 * { key, label, why, full, busy }: ``key`` is one of the four, or '' for an order that is cancelled, refunded, not paid yet
 * or only kept for the record (``label`` then says which). ``why``: in a few words; ``full``: all of it, for the tooltip.
 */
export function usStatus(o) {
    const pc = o.purchase_check;
    const at = (key, why = '', full = why, busy = false) => ({ key, label: US_STATUS_LABELS[key], why, full, busy });
    const none = (label) => ({ key: '', label, why: '', full: '', busy: false });
    if (o.is_history) return none('History');
    if (o.status === 'cancelled') return none('Cancelled');
    if (o.status === 'refunded') return none('Refunded');
    const numbers = o.tracking?.current || [];
    if (SHIPPED.includes(o.status) || numbers.some((t) => UPLOADED.includes(t.upload_status))) return at('completed');
    if (notPaid(o)) return none('Not paid yet');
    if (!pc) return at('attention', 'Not checked yet', 'The bot has not checked this order yet: click Recheck in its details');
    if (pc.purchase_status === 'purchased') {
        if (o.tracking?.status === 'cancelled') return at('attention', 'Cancelled at the vendor', o.tracking.note || undefined);
        const failed = numbers.find((t) => UPLOAD_FAILED.includes(t.upload_status));
        if (failed) return at('attention', 'Tracking upload failed', failed.upload_note || undefined);
        return at('purchased');
    }
    if (pc.purchase_status === 'queued') return at('ready', 'Waiting to buy', undefined, true);
    if (pc.purchase_status === 'purchasing') return at('ready', 'Buying now', undefined, true);
    if (pc.bought_before) return at('attention', 'Bought before, check the vendor', pc.purchase_error);
    if (pc.purchase_status === 'failed') {
        const more = pc.may_be_paid ? ' · may be paid, check the vendor' : pc.status === 'buyable' ? ' · can retry' : '';
        return at('attention', `Purchase failed${more}`, pc.purchase_error || undefined);
    }
    if (pc.status === 'checking') return at('ready', 'Checking', 'The bot is checking the price and stock', true);
    if (pc.status === 'blocked') {
        const reasons = pc.reasons || [];
        const first = (reasons[0] || 'Cannot be bought').split(':')[0];
        return at('attention', `${first}${reasons.length > 1 ? ` · +${reasons.length - 1} more` : ''}`, reasons.join('\n') || undefined);
    }
    return at('ready');
}

/** The Status filter and the tabs: 'us:ready', ... */
export const US_FILTERS = Object.fromEntries(Object.entries(US_STATUS_LABELS).map(([key, label]) => [
    `us:${key}`, { label, match: (o) => usStatus(o).key === key },
]));
