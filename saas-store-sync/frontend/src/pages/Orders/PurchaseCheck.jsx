import { useState } from 'react';
import { AlertTriangle, CheckCircle2, ExternalLink, Loader2, Pencil, RefreshCw, ScanSearch, ShoppingCart, Square } from 'lucide-react';
import { usStatus } from './usStatus';

/** Auto Purchasing: stock / profit check for one order, with Process and Force process. */

function money(cents) {
    if (cents == null || Number.isNaN(Number(cents))) return '—';
    const n = Number(cents) / 100;
    return `${n < 0 ? '-' : ''}A$${Math.abs(n).toFixed(2)}`;
}

/** What Force process accepts for this order, in words: a loss, a delivery later than the bot's limit, or both. */
export function forceText(check) {
    const why = check?.force_reasons || (check?.can_force ? ['loss'] : []);
    const loss = why.includes('loss');
    const late = why.includes('late');
    return {
        loss,
        late,
        title: loss && late ? 'Buy at a loss with a late delivery?' : late ? 'Buy with a late delivery?' : 'Buy this order at a loss?',
        hint: `Buy this order even though ${[loss && 'it makes a loss', late && 'the delivery is late'].filter(Boolean).join(' and ')}`,
    };
}

export const LINE_RESULT = {
    ok: { label: 'OK', cls: 'text-emerald-700 dark:text-emerald-400' },
    not_mapped: { label: 'Not mapped', cls: 'text-rose-600 dark:text-rose-400' },
    other_vendor: { label: 'Other vendor', cls: 'text-amber-700 dark:text-amber-300' },
    out_of_stock: { label: 'Out of stock', cls: 'text-rose-600 dark:text-rose-400' },
    stock_unknown: { label: 'Stock unknown', cls: 'text-amber-700 dark:text-amber-300' },
    scrape_failed: { label: 'Scrape failed', cls: 'text-amber-700 dark:text-amber-300' },
    other_product: { label: 'Product changed', cls: 'text-rose-600 dark:text-rose-400' },
    no_delivery: { label: 'No delivery', cls: 'text-rose-600 dark:text-rose-400' },
};

/** Where a line's shipping came from (hover the amount for the vendor's own wording). */
const SHIPPING_SOURCE = {
    quoted: 'vendor quote',
    page: 'item page (not postcode)',
    included: 'in price',
    feed: 'feed price',
    none: 'none shown',
    laptop: 'checked at checkout',
};

/** "Thu, 3 Dec 2026" from the bot's ISO delivery date. */
function deliveryDay(iso) {
    if (!iso) return '';
    const d = new Date(`${iso}T00:00:00`);
    return Number.isNaN(d.getTime())
        ? iso
        : d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
}

/** Delivery the laptop bot picked at checkout: date, days from purchase, fee; amber when later than 8 days. */
function DeliveryNote({ delivery }) {
    if (!delivery?.date) return null;
    const fee = delivery.fee_cents == null ? '' : delivery.fee_cents === 0 ? ' · delivery free' : ` · delivery ${money(delivery.fee_cents)}`;
    return (
        <p className={`mt-1 ${delivery.late ? 'font-medium text-amber-700 dark:text-amber-300' : ''}`} title={delivery.text || undefined}>
            Arrives by {deliveryDay(delivery.date)}
            {delivery.days != null && ` (${delivery.days} days)`}
            {fee}
            {delivery.late && ' · later than 8 days'}
        </p>
    );
}

/** True while the order is being bought or was bought: no Recheck, no second Process. */
export function purchaseLocked(check) {
    return ['queued', 'purchasing', 'purchased'].includes(check?.purchase_status);
}

/** ``newerDay``: the Tracking column shows the arrival day of the vendor's page, so the day of the checkout is left out. */
export function PurchaseCheckBadge({ check, newerDay = false }) {
    if (!check) return null;
    if (check.purchase_status === 'queued' || check.purchase_status === 'purchasing') {
        return (
            <span className="mt-1 inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-xs font-medium text-sky-700 dark:bg-sky-900/30 dark:text-sky-300">
                <Loader2 className="h-3 w-3 animate-spin" /> {check.purchase_status === 'queued' ? 'Waiting to buy' : 'Buying'}
            </span>
        );
    }
    if (check.purchase_status === 'purchased') {
        const delivery = check.delivery?.date && !newerDay ? check.delivery : null;
        return (
            <>
                <span
                    title={check.purchase_error || undefined}
                    className="mt-1 inline-block rounded-full bg-emerald-100 px-2 py-0.5 text-xs font-semibold text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-200"
                >
                    Purchased{check.vendor_order_number ? ` · ${check.vendor_order_number}` : ''}{check.purchased_manually ? ' · by you' : ''}{check.purchase_error ? ' (!)' : ''}
                </span>
                {delivery && (
                    <span
                        title={delivery.late ? 'Arrives later than 8 days after purchase' : undefined}
                        className={`mt-1 inline-block rounded-full px-2 py-0.5 text-xs font-medium ${delivery.late
                            ? 'bg-amber-50 text-amber-800 dark:bg-amber-900/30 dark:text-amber-200'
                            : 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300'}`}
                    >
                        Arrives {deliveryDay(delivery.date)}
                    </span>
                )}
            </>
        );
    }
    if (check.purchase_status === 'failed') {
        return (
            <span title={check.purchase_error} className="mt-1 inline-block rounded-full bg-rose-50 px-2 py-0.5 text-xs font-medium text-rose-700 dark:bg-rose-900/30 dark:text-rose-300">
                {check.bought_before ? 'Bought before' : 'Purchase failed'}
            </span>
        );
    }
    if (check.status === 'checking') {
        return (
            <span className="mt-1 inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-xs font-medium text-sky-700 dark:bg-sky-900/30 dark:text-sky-300">
                <Loader2 className="h-3 w-3 animate-spin" /> Checking
            </span>
        );
    }
    if (check.status === 'buyable') {
        return (
            <span className="mt-1 inline-block rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300">
                Ready to buy · {money(check.earning_cents)}
            </span>
        );
    }
    const first = (check.reasons || [])[0] || 'Blocked';
    const short = first.split(':')[0];
    return (
        <span
            title={(check.reasons || []).join('\n')}
            className="mt-1 inline-block rounded-full bg-rose-50 px-2 py-0.5 text-xs font-medium text-rose-700 dark:bg-rose-900/30 dark:text-rose-300"
        >
            {short}{(check.reasons || []).length > 1 ? ` +${check.reasons.length - 1}` : ''}
        </span>
    );
}

const PILL = 'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium';
const PILL_TONE = {
    green: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300',
    blue: 'bg-sky-50 text-sky-700 dark:bg-sky-900/30 dark:text-sky-300',
    red: 'bg-rose-50 text-rose-700 dark:bg-rose-900/30 dark:text-rose-300',
    grey: 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
};

/** Orders table: one pill for where the order is (ready, purchased, failed…) and one plain line with the
 *  marketplace status and the detail (vendor order number, earning, delivery day). */
export function PurchaseStatusSummary({ check, statusLabel, statusTone = 'grey', extra = null, action = null, newerDay = false }) {
    const closed = statusTone === 'red';
    let pill;
    let tone = 'grey';
    let title;
    const detail = [];
    let late = false;
    if (!check) {
        pill = statusLabel;
        tone = statusTone;
    } else if (check.purchase_status === 'queued' || check.purchase_status === 'purchasing') {
        pill = <><Loader2 className="h-3 w-3 animate-spin" />{check.purchase_status === 'queued' ? 'Waiting to buy' : 'Buying'}</>;
        tone = 'blue';
    } else if (check.purchase_status === 'purchased') {
        pill = `Purchased${check.purchase_error ? ' (!)' : ''}`;
        tone = 'green';
        title = check.purchase_error || undefined;
        if (check.vendor_order_number) detail.push(check.vendor_order_number);
        if (check.purchased_manually) detail.push('by you');
        if (check.delivery?.date && !newerDay) {
            detail.push(`Arrives ${deliveryDay(check.delivery.date)}`);
            late = !!check.delivery.late;
        }
    } else if (check.purchase_status === 'failed') {
        pill = check.bought_before ? 'Bought before' : 'Purchase failed';
        tone = 'red';
        title = check.purchase_error || undefined;
        if (check.bought_before) detail.push('check the vendor');
        else if (check.may_be_paid) detail.push('may be paid, check the vendor');
        else if (check.status === 'buyable') detail.push('can retry');
    } else if (check.status === 'checking') {
        pill = <><Loader2 className="h-3 w-3 animate-spin" />Checking</>;
        tone = 'blue';
    } else if (check.status === 'buyable') {
        pill = 'Ready to buy';
        tone = 'green';
        detail.push(`earns ${money(check.earning_cents)}`);
    } else if (check.status === 'not_checked' || !check.status) {
        pill = 'Not checked';
    } else {
        const reasons = check.reasons || [];
        pill = (reasons[0] || 'Blocked').split(':')[0];
        tone = 'red';
        title = reasons.join('\n') || undefined;
        if (reasons.length > 1) detail.push(`+${reasons.length - 1} more`);
    }
    return (
        <div className="min-w-0 space-y-0.5 leading-5">
            <span title={title || (typeof pill === 'string' ? pill : undefined)} className={`${PILL} max-w-full align-middle ${PILL_TONE[tone]}`}>
                <span className="truncate [&>svg]:mr-1 [&>svg]:inline">{pill}</span>
            </span>
            {(check || extra) && (
                <p title={[check && statusLabel, ...detail].filter(Boolean).join(' · ')} className="truncate text-xs leading-snug text-slate-500 dark:text-slate-400">
                    {check && <span className={closed ? 'font-medium text-rose-600 dark:text-rose-400' : ''}>{statusLabel}</span>}
                    {detail.map((d, i) => (
                        <span key={i} className={late && i === detail.length - 1 ? 'text-amber-600 dark:text-amber-400' : ''}>
                            {(check || i > 0) ? ' · ' : ''}{d}
                        </span>
                    ))}
                    {extra}
                </p>
            )}
            {action}
        </div>
    );
}

const usMoney = (cents) => `${Number(cents) < 0 ? '-' : ''}$${(Math.abs(Number(cents)) / 100).toFixed(2)}`;
const US_TONE = { ready: 'green', purchased: 'blue', completed: 'green', attention: 'red' };

/** US stores: one of the four statuses, and one line with the vendor's order number, or why it needs attention. */
export function UsStatusSummary({ order, extra = null, action = null, newerDay = false }) {
    const s = usStatus(order);
    const check = order.purchase_check;
    const bought = check?.purchase_status === 'purchased';
    const detail = [];
    if (s.why) detail.push(s.why);
    if (s.key === 'ready' && !s.why && check?.earning_cents != null) detail.push(`earns ${usMoney(check.earning_cents)}`);
    if (s.key === 'ready' && (check?.lines || []).some((ln) => ln.item_no > 0 && ln.result === 'ok')) detail.push('with the alternative');
    if (bought && check.vendor_order_number) detail.push(check.vendor_order_number);
    if (bought && check.purchased_manually) detail.push('by you');
    const delivery = bought && s.key === 'purchased' && !newerDay ? check.delivery : null;
    const note = bought && check.purchase_error ? check.purchase_error : '';
    return (
        <div className="min-w-0 space-y-0.5 leading-5">
            <span title={s.full || s.label} className={`${PILL} max-w-full align-middle ${PILL_TONE[US_TONE[s.key] || 'grey']} ${s.key === 'completed' ? 'font-semibold' : ''}`}>
                {s.busy && <Loader2 className="h-3 w-3 shrink-0 animate-spin" />}
                {s.key === 'completed' && <CheckCircle2 className="h-3 w-3 shrink-0" />}
                <span className="truncate">{s.label}{note ? ' (!)' : ''}</span>
            </span>
            {(detail.length > 0 || delivery?.date || extra) && (
                <p
                    title={[s.full || s.why, ...detail.slice(s.why ? 1 : 0), note].filter(Boolean).join('\n')}
                    className="line-clamp-2 text-xs leading-snug text-slate-500 dark:text-slate-400"
                >
                    {detail.join(' · ')}
                    {delivery?.date && (
                        <span className={delivery.late ? 'text-amber-600 dark:text-amber-400' : ''}>
                            {detail.length > 0 ? ' · ' : ''}Arrives {deliveryDay(delivery.date)}
                        </span>
                    )}
                    {extra}
                </p>
            )}
            {action}
        </div>
    );
}

function SumRow({ label, value, strong, tone }) {
    return (
        <div className="flex items-baseline justify-between gap-4">
            <dt className="text-slate-500 dark:text-slate-400">{label}</dt>
            <dd className={`tabular-nums ${strong ? 'font-semibold' : ''} ${tone || 'text-slate-900 dark:text-slate-100'}`}>{value}</dd>
        </div>
    );
}

function VendorOrderNumberEdit({ check, onSave, saving }) {
    const unread = !check.vendor_order_number || /UNREAD/i.test(check.vendor_order_number);
    const [open, setOpen] = useState(false);
    const [value, setValue] = useState('');
    if (!onSave) return null;
    if (!open && !unread) {
        return (
            <button
                type="button"
                onClick={() => { setValue(check.vendor_order_number || ''); setOpen(true); }}
                className="mt-1 inline-flex items-center gap-0.5 text-xs font-normal text-emerald-700 underline-offset-2 hover:underline dark:text-emerald-300"
                title="Change the vendor order number"
            >
                <Pencil className="h-3 w-3" /> Edit vendor order number
            </button>
        );
    }
    const save = (e) => {
        e.preventDefault();
        if (!value.trim()) return;
        Promise.resolve(onSave(value.trim())).then((ok) => { if (ok !== false) setOpen(false); });
    };
    return (
        <form onSubmit={save} className="mt-2 flex flex-wrap items-center gap-2">
            <label className="text-xs font-medium text-emerald-900 dark:text-emerald-100" htmlFor={`von-${check.order_id || ''}`}>
                Vendor order number
            </label>
            <input
                id={`von-${check.order_id || ''}`}
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder="e.g. 503-7159982-8255043"
                className="min-h-8 w-56 rounded-md border border-emerald-300 bg-white px-2 text-xs text-slate-900 dark:border-emerald-700 dark:bg-slate-900 dark:text-slate-100"
            />
            <button
                type="submit"
                disabled={saving || !value.trim()}
                className="inline-flex min-h-8 items-center rounded-md bg-emerald-600 px-2.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-60"
            >
                {saving ? 'Saving…' : 'Save'}
            </button>
            {!unread && (
                <button type="button" onClick={() => setOpen(false)} className="text-xs text-slate-600 dark:text-slate-300">
                    Cancel
                </button>
            )}
        </form>
    );
}

export function AttentionNote({ text }) {
    return (
        <p className="mt-2 flex w-full items-start gap-1.5 rounded-md border border-amber-300 bg-amber-50 px-2.5 py-1.5 text-xs font-medium text-amber-800 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-200">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> Action needed on the laptop: {text}
        </p>
    );
}

function RecheckOrderIdButton({ check, onRecheckOrderId, busy }) {
    if (!onRecheckOrderId || !check?.can_recheck_order_id) return null;
    if (check.order_id_lookup_pending) {
        return (
            <>
                <p className="mt-2 flex items-center gap-1.5 text-xs text-sky-700 dark:text-sky-300">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" /> The laptop is looking up the vendor order number…
                </p>
                {check.attention && <AttentionNote text={check.attention} />}
            </>
        );
    }
    return (
        <button
            type="button"
            onClick={onRecheckOrderId}
            disabled={busy}
            className="mt-2 inline-flex min-h-8 items-center gap-1 rounded-md border border-sky-300 bg-white px-2.5 text-xs font-medium text-sky-700 hover:bg-sky-50 disabled:opacity-60 dark:border-sky-700 dark:bg-slate-900 dark:text-sky-300"
            title="The laptop opens the vendor's order list in the purchase account and finds this order's number. Nothing is bought."
        >
            <ScanSearch className="h-3.5 w-3.5" /> {busy ? 'Sending…' : 'Recheck order ID'}
        </button>
    );
}

function PurchaseStatusNote({ check, onStop, stopping, onSaveVendorNumber, savingVendorNumber, onRecheckOrderId, recheckingOrderId }) {
    const ps = check?.purchase_status;
    if (!ps) return null;
    const when = (iso) => (iso ? new Date(iso).toLocaleString() : '');
    if (ps === 'queued' || ps === 'purchasing') {
        return (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-700 dark:border-sky-800 dark:bg-sky-900/20 dark:text-sky-300">
                <p className="flex items-center gap-1.5">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    {ps === 'queued' ? 'Waiting for the worker laptop to buy this order.' : 'The worker laptop is buying this order.'}
                    {check.purchase_requested_at && <span className="opacity-75">Sent {when(check.purchase_requested_at)}.</span>}
                </p>
                {check.attention && <AttentionNote text={check.attention} />}
                {onStop && (
                    <button
                        type="button"
                        onClick={onStop}
                        disabled={stopping}
                        className="inline-flex min-h-8 items-center gap-1 rounded-md bg-rose-600 px-2.5 text-xs font-medium text-white hover:bg-rose-700 disabled:opacity-60"
                        title="Stop buying this order: the laptop closes the bot within a few seconds"
                    >
                        <Square className="h-3 w-3 fill-current" /> {stopping ? 'Stopping…' : 'Stop'}
                    </button>
                )}
            </div>
        );
    }
    if (ps === 'purchased') {
        return (
            <div className="rounded-md border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-800 dark:border-emerald-700 dark:bg-emerald-900/20 dark:text-emerald-200">
                <p className="font-semibold">
                    Purchased{check.purchased_manually ? ' by you' : ''}{check.vendor_order_number ? ` · vendor order ${check.vendor_order_number}` : ''}
                    {check.purchased_at && <span className="font-normal opacity-75"> · {when(check.purchased_at)}</span>}
                </p>
                <DeliveryNote delivery={check.delivery} />
                <VendorOrderNumberEdit check={check} onSave={onSaveVendorNumber} saving={savingVendorNumber} />
                {check.purchase_error && <p className="mt-1 text-amber-700 dark:text-amber-300">{check.purchase_error}</p>}
                <RecheckOrderIdButton check={check} onRecheckOrderId={onRecheckOrderId} busy={recheckingOrderId} />
            </div>
        );
    }
    return (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-800 dark:bg-rose-900/20 dark:text-rose-300">
            <p>{!check.bought_before && <span className="font-semibold">Purchase failed. </span>}{check.purchase_error}</p>
            <RecheckOrderIdButton check={check} onRecheckOrderId={onRecheckOrderId} busy={recheckingOrderId} />
        </div>
    );
}

/** Mark as purchased: the vendor order number of an order the user bought by hand. */
function MarkPurchasedForm({ onSave, onCancel, saving }) {
    const [value, setValue] = useState('');
    const submit = (e) => {
        e.preventDefault();
        if (value.trim()) onSave(value.trim());
    };
    return (
        <form onSubmit={submit} className="mb-3 flex flex-wrap items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 dark:border-emerald-800 dark:bg-emerald-900/20">
            <label htmlFor="mark-purchased-number" className="text-xs font-medium text-emerald-900 dark:text-emerald-100">
                Vendor order number
            </label>
            <input
                id="mark-purchased-number"
                autoFocus
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder="e.g. 503-7159982-8255043"
                className="min-h-8 w-60 rounded-md border border-emerald-300 bg-white px-2 text-xs text-slate-900 dark:border-emerald-700 dark:bg-slate-900 dark:text-slate-100"
            />
            <button
                type="submit"
                disabled={saving || !value.trim()}
                className="inline-flex min-h-8 items-center rounded-md bg-emerald-600 px-2.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-60"
            >
                {saving ? 'Saving…' : 'Save as purchased'}
            </button>
            <button type="button" onClick={onCancel} className="text-xs text-slate-600 dark:text-slate-300">Cancel</button>
            <p className="w-full text-xs text-emerald-800 dark:text-emerald-200">
                The order is saved as purchased by you and the order bot will not buy it. Tracking can then be read or entered.
            </p>
        </form>
    );
}

export function PurchaseCheckPanel({ check, onRecheck, rechecking, onProcess, onForce, processing, onStop, stopping,
    onSaveVendorNumber, savingVendorNumber, onRecheckOrderId, recheckingOrderId, onMarkPurchased, markingPurchased, itemIdButton = null }) {
    const [markOpen, setMarkOpen] = useState(false);
    const lines = check?.lines || [];
    const checking = check?.status === 'checking';
    const buyable = check?.status === 'buyable';
    const locked = purchaseLocked(check);
    const earning = check?.earning_cents;
    const feeLabel = lines.some((ln) => ln.commission_cents != null)
        ? 'Fee (commission from file)'
        : lines.find((ln) => ln.fee_percent)
            ? `Fee (${Number(lines.find((ln) => ln.fee_percent).fee_percent)}%)`
            : 'Fee';
    return (
        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3.5 dark:border-slate-700 dark:bg-slate-800/40">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
                    Auto Purchasing check
                </p>
                <div className="flex flex-wrap items-center gap-2">
                    {itemIdButton}
                    {!locked && (
                        <button
                            type="button"
                            onClick={onRecheck}
                            disabled={rechecking || checking}
                            className="inline-flex min-h-8 items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 disabled:opacity-50 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-200"
                            title="Find the catalog mapping again and re-read the vendor price and stock"
                        >
                            <RefreshCw className={`h-3.5 w-3.5 ${rechecking || checking ? 'animate-spin' : ''}`} />
                            {checking ? 'Checking…' : 'Recheck'}
                        </button>
                    )}
                    {buyable && !locked && onProcess && (
                        <button
                            type="button"
                            onClick={onProcess}
                            disabled={processing}
                            className="inline-flex min-h-8 items-center gap-1 rounded-md bg-emerald-600 px-2.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-60"
                            title="Buy this order from the store's Auto buying vendor on the worker laptop"
                        >
                            <ShoppingCart className="h-3.5 w-3.5" /> {processing ? 'Sending…' : 'Process'}
                        </button>
                    )}
                    {check?.can_force && !locked && onForce && (
                        <button
                            type="button"
                            onClick={onForce}
                            disabled={processing}
                            className="inline-flex min-h-8 items-center gap-1 rounded-md bg-amber-500 px-2.5 text-xs font-medium text-white hover:bg-amber-600 disabled:opacity-60"
                            title={forceText(check).hint}
                        >
                            <AlertTriangle className="h-3.5 w-3.5" /> {processing ? 'Sending…' : 'Force process'}
                        </button>
                    )}
                    {!locked && onMarkPurchased && (
                        <button
                            type="button"
                            onClick={() => setMarkOpen((v) => !v)}
                            className="inline-flex min-h-8 items-center gap-1 rounded-md border border-emerald-300 bg-white px-2.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50 dark:border-emerald-700 dark:bg-slate-900 dark:text-emerald-300"
                            title="You bought this order yourself (the order bot was not used): enter the vendor order number"
                            aria-expanded={markOpen}
                        >
                            <CheckCircle2 className="h-3.5 w-3.5" /> Mark as purchased
                        </button>
                    )}
                </div>
            </div>
            {!locked && onMarkPurchased && markOpen && (
                <MarkPurchasedForm
                    saving={markingPurchased}
                    onCancel={() => setMarkOpen(false)}
                    onSave={(n) => Promise.resolve(onMarkPurchased(n)).then((ok) => { if (ok !== false) setMarkOpen(false); })}
                />
            )}

            {!check ? (
                <p className="text-sm text-slate-500 dark:text-slate-400">Not checked yet. Click Recheck.</p>
            ) : checking && !lines.length ? (
                <p className="text-sm text-slate-500 dark:text-slate-400">Checking catalog mapping, vendor price and stock…</p>
            ) : (
                <div className="space-y-3">
                    <PurchaseStatusNote check={check} onStop={onStop} stopping={stopping}
                        onSaveVendorNumber={onSaveVendorNumber} savingVendorNumber={savingVendorNumber}
                        onRecheckOrderId={onRecheckOrderId} recheckingOrderId={recheckingOrderId} />
                    {check.forced_at && (
                        <p className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-200">
                            Force processed{check.forced_loss_cents != null && ` at a loss of ${money(Math.abs(check.forced_loss_cents))}`}
                            {check.forced_late && `${check.forced_loss_cents != null ? ' and' : ''} with a late delivery accepted`} on {new Date(check.forced_at).toLocaleString()}.
                        </p>
                    )}
                    {!locked && (check.reasons || []).length > 0 && (
                        <ul className="space-y-1 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-800 dark:bg-rose-900/20 dark:text-rose-300">
                            {check.reasons.map((r) => <li key={r}>{r}</li>)}
                        </ul>
                    )}
                    {buyable && !check.purchase_status && (
                        <p className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-700 dark:border-emerald-800 dark:bg-emerald-900/20 dark:text-emerald-300">
                            Ready to buy: every item is in stock at the vendor and the order makes {money(earning)}.
                            Click Process to buy it on the worker laptop.
                        </p>
                    )}
                    <div className="@container/check rounded-md border border-slate-200 dark:border-slate-700">
                        <table className="w-full text-xs @max-[42rem]/check:[&_thead]:hidden @max-[42rem]/check:[&_tr]:grid @max-[42rem]/check:[&_tr]:grid-cols-2 @max-[42rem]/check:[&_td]:text-left @max-[42rem]/check:[&_td]:before:block @max-[42rem]/check:[&_td]:before:font-sans @max-[42rem]/check:[&_td]:before:text-slate-500 @max-[42rem]/check:[&_td]:before:content-[attr(data-label)] dark:@max-[42rem]/check:[&_td]:before:text-slate-400">
                            <thead className="bg-white text-left text-slate-500 dark:bg-slate-900 dark:text-slate-400">
                                <tr>
                                    <th className="px-2.5 py-2 font-semibold">Marketplace SKU</th>
                                    <th className="px-2.5 py-2 font-semibold">Vendor / Vendor ID</th>
                                    <th className="px-2.5 py-2 text-right font-semibold">Qty</th>
                                    <th className="px-2.5 py-2 text-right font-semibold">Vendor price</th>
                                    <th className="px-2.5 py-2 text-right font-semibold">Stock</th>
                                    <th className="px-2.5 py-2 text-right font-semibold">Cost</th>
                                    <th className="px-2.5 py-2 text-right font-semibold">Shipping</th>
                                    <th className="px-2.5 py-2 font-semibold">Result</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-100 bg-white dark:divide-slate-800 dark:bg-slate-900/40">
                                {lines.map((ln, i) => {
                                    const res = LINE_RESULT[ln.result] || { label: ln.result, cls: '' };
                                    return (
                                        <tr key={`${ln.sku}-${i}`} className="align-top">
                                            <td data-label="Marketplace SKU" className="px-2.5 py-2 font-mono text-xs text-slate-700 dark:text-slate-300">{ln.sku}</td>
                                            <td data-label="Vendor / Vendor ID" className="px-2.5 py-2 text-slate-700 dark:text-slate-300">
                                                {ln.vendor_name || ln.vendor_code || '—'}
                                                {ln.item_no > 0 && <span className="text-slate-500 dark:text-slate-400"> (alternative {ln.item_no})</span>}
                                                {ln.vendor_id && <span className="block font-mono text-xs text-slate-500 dark:text-slate-400">{ln.vendor_id}</span>}
                                                {ln.vendor_url && (
                                                    <a href={ln.vendor_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 text-accent-600 hover:underline">
                                                        <ExternalLink className="h-3 w-3" /> Vendor page
                                                    </a>
                                                )}
                                            </td>
                                            <td data-label="Qty" className="px-2.5 py-2 text-right tabular-nums">{ln.quantity}</td>
                                            <td data-label="Vendor price" className="px-2.5 py-2 text-right tabular-nums">
                                                {money(ln.vendor_price_cents)}
                                                {ln.price_source === 'feed' && <span className="block text-xs text-slate-500 dark:text-slate-400">feed</span>}
                                                {ln.price_source === 'laptop' && <span className="block text-xs text-slate-500 dark:text-slate-400">read on the order laptop</span>}
                                            </td>
                                            <td data-label="Stock" className="px-2.5 py-2 text-right tabular-nums">{ln.vendor_stock ?? '—'}</td>
                                            <td data-label="Cost" className="px-2.5 py-2 text-right tabular-nums">{money(ln.cost_cents)}</td>
                                            <td data-label="Shipping" className="px-2.5 py-2 text-right tabular-nums" title={ln.shipping_text || undefined}>
                                                {ln.shipping_cents == null ? '—' : ln.shipping_cents === 0 ? 'Free' : money(ln.shipping_cents)}
                                                {ln.postcode && <span className="block text-xs text-slate-500 dark:text-slate-400">to {ln.postcode}</span>}
                                                {SHIPPING_SOURCE[ln.shipping_source] && (
                                                    <span className="block text-xs text-slate-500 dark:text-slate-400">{SHIPPING_SOURCE[ln.shipping_source]}</span>
                                                )}
                                            </td>
                                            <td data-label="Result" className={`px-2.5 py-2 ${res.cls}`}>
                                                <span className="font-medium">{res.label}</span>
                                                {ln.message && ln.result !== 'ok' && <span className="block text-xs opacity-80">{ln.message}</span>}
                                                {(ln.tried || []).map((t) => (
                                                    <span key={t.vendor_url} title={t.message || undefined} className="block text-xs text-slate-500 dark:text-slate-400">
                                                        {t.item_no ? `Alternative ${t.item_no}` : 'First item'}{' '}
                                                        <a href={t.vendor_url} target="_blank" rel="noreferrer" className="font-mono hover:underline">{t.vendor_id}</a>: {t.why}
                                                    </span>
                                                ))}
                                                {lines.length > 1 && ln.vendor_order_number && (
                                                    <span className="block font-mono text-xs text-slate-500 dark:text-slate-400">Order {ln.vendor_order_number}</span>
                                                )}
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                    <dl className="ml-auto max-w-xs space-y-1 text-sm">
                        <SumRow label="Total Sale" value={money(check.total_sale_cents)} />
                        <SumRow label={feeLabel} value={check.fee_cents == null ? '—' : `- ${money(check.fee_cents)}`} />
                        <SumRow label="After Fees" value={money(check.after_fees_cents)} />
                        <SumRow label="Cost" value={check.cost_cents == null ? '—' : `- ${money(check.cost_cents)}`} />
                        <SumRow label="Vendor shipping" value={check.shipping_cents == null ? '—' : `- ${money(check.shipping_cents)}`} />
                        {check.delivery?.checkout_extra_cents ? (
                            <SumRow
                                label="Extra at checkout (delivery)"
                                value={`- ${money(check.delivery.checkout_extra_cents)}`}
                                tone="text-rose-600 dark:text-rose-400"
                            />
                        ) : null}
                        <SumRow
                            label="Earning"
                            value={money(earning)}
                            strong
                            tone={earning == null ? undefined : earning > 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}
                        />
                    </dl>
                    {check.checked_at && (
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            Checked {new Date(check.checked_at).toLocaleString()}
                        </p>
                    )}
                </div>
            )}
        </div>
    );
}
