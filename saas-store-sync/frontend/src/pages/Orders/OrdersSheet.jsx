import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
    AlertCircle, AlertTriangle, BadgePercent, Ban, CheckCircle2, ExternalLink, Filter, Link2, Loader2, Redo2, RefreshCw, RotateCcw,
    ShoppingCart, Square, Truck, Undo2, UploadCloud, X,
} from 'lucide-react';
import { trackingArrival, trackingText } from './OrderTracking';
import { forceText } from './PurchaseCheck';
import { usStatus } from './usStatus';
import { itemIdAction } from './ItemIdModal';

// Orders Sheet: the orders on this page as a spreadsheet. Type, paste (from Excel or Google
// Sheets), clear, undo; every change saves at once. Customer, address and notes edits are kept
// over the marketplace data (Fetch does not undo them); grey cells are read-only.
// What the orders table or an order's details show belongs in SHEET_COLUMNS too.

const WIDTHS_KEY = 'ordersSheetWidths';

function money(cents, currency = 'AUD') {
    if (cents == null || Number.isNaN(Number(cents))) return '';
    return `${currency === 'AUD' ? 'A$' : `${currency} `}${(Number(cents) / 100).toFixed(2)}`;
}

/** 31/12/2026; ``us`` (US stores): 12/31/2026, the day in New York. */
function day(value, us = false) {
    if (!value) return '';
    const m = typeof value === 'string' && /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
    if (m && value.length === 10) return us ? `${m[2]}/${m[3]}/${m[1]}` : `${m[3]}/${m[2]}/${m[1]}`;
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    return d.toLocaleDateString(us ? 'en-US' : 'en-AU', {
        day: '2-digit', month: '2-digit', year: 'numeric', timeZone: us ? 'America/New_York' : undefined,
    });
}

/** When the order was placed on the marketplace. The day it came into the app is never shown for a US order from a file. */
export const placedAt = (o, us) =>
    o.details?.dates?.orderedAt || (us && o.raw_response_json?.source === 'order_file' ? '' : o.created_at);
const orderDay = (o, us) => day(placedAt(o, us), us);
/** Etsy's ship day in Etsy's own words: "Jan 4, 2027", and "Ship today" on that day (New York) while the order is open. */
export function shipByText(o) {
    const iso = o.details?.dates?.shipBy;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return iso || '';
    const open = !o.is_history && !['cancelled', 'refunded', 'shipping_complete'].includes(o.status);
    if (open && iso === new Date().toLocaleDateString('sv-SE', { timeZone: 'America/New_York' })) return 'Ship today';
    return new Date(`${iso}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

const isPurchased = (o) => o.purchase_check?.purchase_status === 'purchased';
const currentTracking = (o) => (o.tracking?.current || [])[0] || null;
/** 01/04/2027, 01/05/2027 – 01/08/2027 or "Delivered 12/30/2026", as the vendor's page said; before that the day of the
 *  checkout (US stores: the AU bot does not read it). */
const arrivalDay = (o, us) => {
    const a = trackingArrival(o);
    if (!a) return isPurchased(o) ? day(o.purchase_check.delivery?.date, us) : '';
    if (a.delivered) return `Delivered ${day(a.first, us)}`;
    return a.last && a.last !== a.first ? `${day(a.first, us)} – ${day(a.last, us)}` : day(a.first, us);
};
const d = (o) => o.details || {};
const ship = (o) => d(o).shippingAddress || {};

function customerName(o) {
    const c = d(o).customer || {};
    if (o.edits?.name) return o.edits.name.value;
    return c.name || [c.firstName, c.lastName].filter(Boolean).join(' ') || '';
}

/** The vendor items of the order, as the check found them: [{ text: 'Amazon B0ABCDEFGH', url }]. */
function sources(o) {
    const found = new Map();
    (o.purchase_check?.lines || []).forEach((ln) => {
        const url = (ln?.vendor_url || '').trim();
        if (url && !found.has(url)) found.set(url, [ln.vendor_name || ln.vendor_code || 'Source', ln.vendor_id].filter(Boolean).join(' '));
    });
    if (!found.size) (d(o).sourceLinks || []).filter(Boolean).forEach((url) => found.set(url, url));
    return [...found].map(([url, text]) => ({ url, text }));
}

/** Why the order cannot be bought, why buying failed, or what the laptop waits for. */
function problem(o) {
    const pc = o.purchase_check;
    if (!pc || ['cancelled', 'refunded'].includes(o.status)) return '';
    let text = '';
    if (['queued', 'purchasing'].includes(pc.purchase_status)) text = pc.attention;
    else if (pc.purchase_status === 'purchased') text = pc.purchase_error;
    else if (pc.purchase_status === 'failed') text = [pc.may_be_paid && !pc.bought_before ? 'May be paid, check the vendor.' : '', pc.purchase_error].filter(Boolean).join(' ');
    else if (pc.status && !['checking', 'buyable', 'not_checked'].includes(pc.status)) text = (pc.reasons || []).join(' · ') || 'Blocked';
    if (!text && pc.purchase_status === 'purchased') {    // cancelled at the vendor, or the tracking upload failed
        const s = usStatus(o);
        if (s.key === 'attention') text = s.full && s.full !== s.why ? `${s.why}: ${s.full}` : s.why;
    }
    return (text || '').replace(/\s+/g, ' ').trim();
}

const FROM_CHECK = 'From the purchase check and the vendor (read-only)';

/** Sheet columns. ``edit`` says when a cell can be typed in; read-only cells are grey. ``day``: a date column, shown the
 *  US way in a US store. ``sort``: what its filter list is sorted by, else the text. ``links``: pages that a cell opens. */
export const SHEET_COLUMNS = [
    { key: 'invoice', label: 'Order', w: 130, get: (o) => o.invoice_number || o.external_order_key || '' },
    { key: 'date', label: 'Date', w: 92, get: (o) => orderDay(o), day: orderDay },
    { key: 'ship_by', label: 'Ship by', w: 108, etsyOnly: true, get: shipByText, sort: (o) => o.details?.dates?.shipBy },
    { key: 'status', label: 'Status', w: 120 },
    { key: 'name', label: 'Name', w: 160, get: customerName, edit: () => true },
    { key: 'phone', label: 'Phone', w: 120, get: (o) => d(o).customer?.phone || '', edit: () => true },
    { key: 'email', label: 'Email', w: 190, get: (o) => d(o).customer?.email || '', edit: () => true },
    { key: 'company', label: 'Company', w: 130, get: (o) => ship(o).company || d(o).customer?.company || '', edit: () => true },
    { key: 'line1', label: 'Address 1', w: 190, get: (o) => ship(o).line1 || '', edit: () => true },
    { key: 'line2', label: 'Address 2', w: 130, get: (o) => ship(o).line2 || '', edit: () => true },
    { key: 'city', label: 'Suburb', w: 120, get: (o) => ship(o).city || '', edit: () => true },
    { key: 'state', label: 'State', w: 64, get: (o) => ship(o).state || '', edit: () => true },
    { key: 'postcode', label: 'Postcode', w: 80, get: (o) => ship(o).postcode || '', edit: () => true },
    { key: 'country', label: 'Country', w: 72, get: (o) => ship(o).country || '', edit: () => true },
    {
        key: 'items', label: 'Items', w: 200,
        get: (o) => (d(o).lineItems || []).map((it) => `${it?.sku || it?.title || '?'} ×${it?.quantity ?? 1}`).join(', '),
    },
    { key: 'total', label: 'Total', w: 90, align: 'right', get: (o) => money(d(o).totals?.totalCents ?? o.total_amount_cents, d(o).totals?.currency || 'AUD') },
    { key: 'source', label: 'Source', w: 180, usOnly: true, why: FROM_CHECK, get: (o) => sources(o).map((s) => s.text).join(', '), links: sources },
    {
        key: 'profit', label: 'Profit', w: 104, usOnly: true, align: 'right', why: FROM_CHECK,
        get: (o) => money(o.purchase_check?.earning_cents, d(o).totals?.currency || 'USD'),
    },
    { key: 'problem', label: 'Problem', w: 200, usOnly: true, why: FROM_CHECK, get: problem },
    {
        key: 'vendor_po', label: 'Vendor PO', w: 150, get: (o) => o.purchase_check?.vendor_order_number || '',
        edit: isPurchased, why: 'Only a purchased order has a vendor order number.',
    },
    {
        key: 'tracking', label: 'Tracking', w: 150, get: (o) => currentTracking(o)?.tracking_number || '',
        edit: (o) => isPurchased(o) || !!currentTracking(o), why: 'Tracking is added once the order is purchased.',
    },
    {
        key: 'carrier', label: 'Carrier', w: 110, get: (o) => currentTracking(o)?.carrier || '',
        edit: (o) => !!currentTracking(o), why: 'Add a tracking number first.',
    },
    { key: 'tracking_state', label: 'Tracking status', w: 170, usOnly: true, why: FROM_CHECK, get: trackingText },
    { key: 'arrives', label: 'Arrives', w: 175, usOnly: true, why: FROM_CHECK, get: (o) => arrivalDay(o), day: arrivalDay, sort: (o) => trackingArrival(o)?.first || o.purchase_check?.delivery?.date },
    { key: 'notes', label: 'Notes', w: 220, get: (o) => d(o).notes || '', edit: () => true },
];

// ---- Processing columns (after Notes): the same buttons as the Table view, one column each ----
const ICONS = { refresh: RefreshCw, cart: ShoppingCart, stop: Square, alert: AlertTriangle, check: CheckCircle2, truck: Truck, upload: UploadCloud, refund: BadgePercent, ban: Ban, link: Link2 };
const TONES = {
    primary: 'bg-emerald-600 text-white hover:bg-emerald-700',
    warn: 'bg-amber-500 text-white hover:bg-amber-600',
    danger: 'bg-rose-600 text-white hover:bg-rose-700',
    dangerOutline: 'border border-rose-300 bg-white text-rose-600 hover:bg-rose-50 dark:border-rose-800 dark:bg-slate-800 dark:text-rose-400 dark:hover:bg-rose-950',
    secondary: 'border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700',
    done: 'text-emerald-600 dark:text-emerald-400',
};
const locked = (o) => ['queued', 'purchasing', 'purchased'].includes(o.purchase_check?.purchase_status);
const uploadDone = (row) => ['manual', 'verified', 'already'].includes(row?.upload_status);
const shipTerminal = (o) => ['cancelled', 'refunded', 'shipping_complete'].includes(o.status);
const noop = () => '';

/** ``spec(o, a)`` says what the button looks like for one order (or null: nothing to press). */
const ACTION_COLUMNS = [
    {
        key: 'a_item', label: 'Item ID', w: 140, buy: true, item: true,
        spec: (o, a) => {
            const lines = a.itemLines(o);
            if (!lines.length) return null;
            return { ...itemIdAction(lines), icon: 'link', run: () => a.itemId(o) };
        },
    },
    {
        key: 'a_recheck', label: 'Recheck', w: 96, buy: true,
        spec: (o, a) => {
            if (o.is_history || locked(o)) return null;
            const checking = o.purchase_check?.status === 'checking';
            return {
                label: checking ? 'Checking…' : 'Recheck', icon: 'refresh', busy: a.busy.recheckingId === o.id || checking,
                title: 'Find the catalog mapping again and re-read the vendor price and stock', run: () => a.recheck(o),
            };
        },
    },
    {
        key: 'a_buy', label: 'Process', w: 100, buy: true,
        spec: (o, a) => {
            const pc = o.purchase_check;
            if (o.is_history || !pc) return null;
            if (pc.purchase_status === 'queued' || pc.purchase_status === 'purchasing') {
                return { label: 'Stop', tone: 'danger', icon: 'stop', busy: a.busy.stoppingId === o.id, title: 'Stop buying this order', run: () => a.stop(o) };
            }
            if (pc.purchase_status === 'purchased') return { label: 'Bought', tone: 'done', icon: 'check', disabled: true, title: 'Already purchased' };
            if (pc.can_force) {
                return { label: 'Force', tone: 'warn', icon: 'alert', busy: a.busy.processingId === o.id, title: forceText(pc).hint, run: () => a.force(o) };
            }
            if (pc.status === 'buyable') {
                return { label: 'Process', tone: 'primary', icon: 'cart', busy: a.busy.processingId === o.id, title: "Buy this order from the store's vendor on the worker laptop", run: () => a.process(o) };
            }
            return null;
        },
    },
    {
        key: 'a_mark', label: 'Mark bought', w: 116, buy: true, typed: true,
        spec: (o, a) => (o.is_history || locked(o) || ['cancelled', 'refunded'].includes(o.status) ? null : {
            label: 'Mark bought', icon: 'check', busy: a.busy.markingPurchasedId === o.id,
            title: 'You bought this order yourself: enter the vendor order number',
        }),
    },
    {
        key: 'a_orderid', label: 'Find order ID', w: 108, buy: true,
        spec: (o, a) => (o.purchase_check?.can_recheck_order_id ? {
            label: 'Find ID', icon: 'refresh', busy: a.busy.recheckingOrderIdId === o.id,
            title: "The laptop finds this order's number in the vendor's order list", run: () => a.recheckOrderId(o),
        } : null),
    },
    {
        key: 'a_track', label: 'Get tracking', w: 112, buy: true,
        spec: (o, a) => {
            const t = o.tracking;
            if (!t) return null;
            if (t.pending || a.busy.gettingTrackingId === o.id) return { label: 'Getting…', busy: true, disabled: true, title: t.note || '' };
            return t.can_get ? { label: 'Get tracking', icon: 'truck', title: 'The laptop reads the tracking now', run: () => a.getTracking(o) } : null;
        },
    },
    {
        key: 'a_upload', label: 'Upload tracking', w: 118, buy: true,
        spec: (o, a) => {
            const row = currentTracking(o);
            if (!row || uploadDone(row)) return null;
            if (row.upload_pending && row.upload_attention) return { label: 'Needs you', title: `Needs you on the laptop: ${row.upload_attention}`, disabled: true };
            if (row.upload_pending || a.busy.uploadingTrackingId === row.id) return { label: 'Uploading…', busy: true, disabled: true };
            return row.can_upload ? { label: 'Upload', icon: 'upload', title: `Upload this number to ${o.tracking.upload_to}`, run: () => a.uploadTracking(o, row) } : null;
        },
    },
    {
        key: 'a_uploaded', label: 'Uploaded', w: 82, buy: true, tick: true,
        spec: (o, a) => {
            const row = currentTracking(o);
            if (!row || !row.can_mark_uploaded) return null;
            const done = uploadDone(row);
            return { checked: done, busy: a.busy.markingUploadedId === row.id, title: 'Tick once the tracking is on the marketplace', run: () => a.markUploaded(o, row, !done) };
        },
    },
    {
        key: 'a_ship', label: 'Ship', w: 80, market: true,
        spec: (o, a) => (a.isFile(o) ? null : { label: 'Ship', icon: 'truck', disabled: shipTerminal(o), title: 'Submit shipping / tracking to the marketplace', run: () => a.ship(o) }),
    },
    {
        key: 'a_complete', label: 'Ship complete', w: 100, market: true,
        spec: (o, a) => (a.isFile(o) || o.shipping_status !== 'submitted' ? null : {
            label: 'Complete', icon: 'check', busy: a.busy.completingId === o.id, title: 'Mark shipping complete', run: () => a.complete(o),
        }),
    },
    {
        key: 'a_refund', label: 'Refund', w: 96, market: true, refund: true,
        spec: (o, a) => (a.isFile(o) || ['cancelled', 'refunded'].includes(o.status) ? null : { label: 'Refund…', icon: 'refund', title: 'Partial refund', run: () => a.refund(o) }),
    },
    {
        key: 'a_cancel', label: 'Cancel', w: 96, market: true, cancel: true,
        spec: (o, a) => (a.isFile(o) || shipTerminal(o) ? null : { label: 'Cancel…', tone: 'dangerOutline', icon: 'ban', title: 'Cancel this order', run: () => a.cancel(o) }),
    },
].map((c) => ({ ...c, action: true, get: noop }));

/** Which processing columns this store / page uses. */
function actionColumnsFor(a) {
    if (!a) return [];
    return ACTION_COLUMNS.filter((c) => (c.buy ? a.autoBuy && (!c.item || a.canItemId) : a.marketShip && (!c.refund || a.canRefund) && (!c.cancel || a.canCancel)));
}

/** A cell's text for filters (the Status column's text comes from the page). ``usDates``: as the Sheet of a US store. */
export function sheetCellValue(o, key, statusText, usDates = false) {
    const col = SHEET_COLUMNS.find((c) => c.key === key);
    if (!col) return '';
    return String((key === 'status' ? statusText(o) : usDates && col.day ? col.day(o, true) : col.get(o)) ?? '');
}

// Cells that cannot be emptied (the server keeps a number once it has one).
const NOT_CLEARABLE = new Set(['vendor_po', 'tracking']);

function parseTsv(text) {
    const rows = [];
    let row = [];
    let cur = '';
    let quoted = false;
    for (let i = 0; i < text.length; i += 1) {
        const ch = text[i];
        if (quoted) {
            if (ch === '"' && text[i + 1] === '"') { cur += '"'; i += 1; } else if (ch === '"') quoted = false;
            else cur += ch;
        } else if (ch === '"' && cur === '') quoted = true;
        else if (ch === '\t') { row.push(cur); cur = ''; } else if (ch === '\n' || ch === '\r') {
            if (ch === '\r' && text[i + 1] === '\n') i += 1;
            row.push(cur); rows.push(row); row = []; cur = '';
        } else cur += ch;
    }
    if (cur !== '' || row.length) { row.push(cur); rows.push(row); }
    return rows;
}

const tsvCell = (v) => (/[\t\n"]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);

function loadWidths() {
    try { return JSON.parse(localStorage.getItem(WIDTHS_KEY) || '{}') || {}; } catch { return {}; }
}

const BLANK = '(Blank)';

/** Google-Sheets-style filter list for one column: search, tick the values to keep. */
function ColumnFilter({ col, anchor, options, selected, onChange, onClose }) {
    const [q, setQ] = useState('');
    const ref = useRef(null);
    useEffect(() => {
        const away = (e) => { if (ref.current && !ref.current.contains(e.target)) onClose(); };
        const esc = (e) => { if (e.key === 'Escape') onClose(); };
        document.addEventListener('mousedown', away);
        document.addEventListener('keydown', esc);
        window.addEventListener('resize', onClose);
        return () => {
            document.removeEventListener('mousedown', away);
            document.removeEventListener('keydown', esc);
            window.removeEventListener('resize', onClose);
        };
    }, [onClose]);
    const all = options.map((o) => o.value);
    const chosen = selected ? new Set(selected) : new Set(all);
    const shown = options.filter((o) => (o.value || BLANK).toLowerCase().includes(q.trim().toLowerCase()));
    const commit = (set) => onChange(all.every((v) => set.has(v)) ? undefined : [...set]);
    const toggle = (v) => { const n = new Set(chosen); if (n.has(v)) n.delete(v); else n.add(v); commit(n); };
    const setShown = (on) => { const n = new Set(chosen); shown.forEach((o) => (on ? n.add(o.value) : n.delete(o.value))); commit(n); };
    const left = Math.max(8, Math.min(anchor.left, window.innerWidth - 268));
    return createPortal(
        <div
            ref={ref}
            role="dialog"
            aria-label={`Filter ${col.label}`}
            style={{ position: 'fixed', top: anchor.bottom + 4, left, width: 256, zIndex: 60 }}
            className="rounded-xl border border-slate-200 bg-white p-2 text-xs shadow-dropdown dark:border-slate-700 dark:bg-slate-800"
        >
            <input
                autoFocus
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder={`Search ${col.label.toLowerCase()}…`}
                aria-label={`Search ${col.label} values`}
                className="mb-2 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-900 outline-none focus:border-accent-500 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100"
            />
            <div className="mb-1 flex items-center justify-between px-1 text-accent-600 dark:text-accent-400">
                <button type="button" onClick={() => setShown(true)} className="hover:underline">Select all{q ? ' shown' : ''}</button>
                <button type="button" onClick={() => setShown(false)} className="hover:underline">Clear{q ? ' shown' : ''}</button>
            </div>
            <ul className="max-h-64 overflow-y-auto">
                {shown.slice(0, 300).map((o) => (
                    <li key={o.value}>
                        <label className="flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 hover:bg-slate-100 dark:hover:bg-slate-700">
                            <input type="checkbox" checked={chosen.has(o.value)} onChange={() => toggle(o.value)} className="h-3.5 w-3.5 shrink-0 accent-accent-600" />
                            <span className={`min-w-0 flex-1 truncate ${o.value ? 'text-slate-800 dark:text-slate-100' : 'italic text-slate-400'}`}>{o.value || BLANK}</span>
                            <span className="shrink-0 tabular-nums text-slate-400">{o.count}</span>
                        </label>
                    </li>
                ))}
                {shown.length === 0 && <li className="px-2 py-3 text-center text-slate-400">No values</li>}
                {shown.length > 300 && <li className="px-2 py-1.5 text-center text-slate-400">Showing 300 of {shown.length}: search to narrow</li>}
            </ul>
            <div className="mt-2 flex items-center justify-between border-t border-slate-100 pt-2 dark:border-slate-700">
                <button type="button" onClick={() => onChange(undefined)} disabled={!selected} className="text-slate-600 hover:underline disabled:opacity-40 dark:text-slate-300">Clear filter</button>
                <button type="button" onClick={onClose} className="rounded-md bg-accent-600 px-2.5 py-1 font-medium text-white hover:bg-accent-700">Done</button>
            </div>
        </div>,
        document.body,
    );
}

function ActionButton({ spec, onRun }) {
    const Icon = spec.busy ? RefreshCw : ICONS[spec.icon];
    return (
        <button
            type="button"
            tabIndex={-1}
            disabled={spec.disabled || spec.busy}
            title={spec.title || spec.label}
            onClick={(e) => { e.stopPropagation(); onRun(); }}
            className={`inline-flex h-6 max-w-full items-center gap-1 rounded-md px-2 text-[11px] font-medium whitespace-nowrap disabled:opacity-60 ${TONES[spec.tone || 'secondary']} ${spec.tone === 'done' ? '!px-0' : ''}`}
        >
            {Icon && <Icon className={`h-3 w-3 shrink-0 ${spec.busy ? 'animate-spin' : ''}`} />}
            <span className="truncate">{spec.label}</span>
        </button>
    );
}

const defaultStatus = (o) => o.purchase_check?.purchase_status || o.purchase_check?.status || o.status || '';

export default function OrdersSheet({
    orders, onSave, statusText = defaultStatus, usDates = false, etsy = false, rowOffset = 0, allOrders = null, colFilters = {}, onColFilters = null, actions = null,
}) {
    const actionCols = useMemo(() => actionColumnsFor(actions), [actions?.autoBuy, actions?.canItemId, actions?.marketShip, actions?.canRefund, actions?.canCancel]); // eslint-disable-line react-hooks/exhaustive-deps
    const cols = useMemo(() => [
        ...SHEET_COLUMNS.filter((c) => (usDates || !c.usOnly) && (etsy || !c.etsyOnly)).map((c) => {
            if (c.key === 'status') return { ...c, get: statusText };
            return c.day && usDates ? { ...c, get: (o) => c.day(o, true) } : c;
        }),
        ...actionCols,
    ], [statusText, usDates, etsy, actionCols]);
    const [filterOpen, setFilterOpen] = useState(null); // { key, rect }
    const [markEdit, setMarkEdit] = useState(null); // { id, value }: typing a vendor order number for Mark bought
    const [active, setActive] = useState(() => ({ r: 0, c: cols.findIndex((c) => c.key === 'name') }));
    const [anchor, setAnchor] = useState(null); // other corner of the selected range
    const [editing, setEditing] = useState(null); // { value }
    const [drafts, setDrafts] = useState({}); // "id:field" -> value shown while it saves
    const [errors, setErrors] = useState({}); // "id:field" -> why it did not save
    const [busy, setBusy] = useState(0);
    const [lastSaved, setLastSaved] = useState(null);
    const [undo, setUndo] = useState([]);
    const [redo, setRedo] = useState([]);
    const [widths, setWidths] = useState(loadWidths);
    const gridRef = useRef(null);
    const dragging = useRef(false);
    const editRef = useRef(null); // the open edit; cleared on save so Enter + blur save once
    editRef.current = editing;
    const posRef = useRef({ active, anchor }); // latest position, for key repeats faster than renders
    posRef.current = { active, anchor };

    const rows = orders.length;
    const r0 = Math.min(active.r, rows - 1);
    const range = useMemo(() => {
        const a = anchor || active;
        return { r1: Math.min(a.r, active.r), r2: Math.max(a.r, active.r), c1: Math.min(a.c, active.c), c2: Math.max(a.c, active.c) };
    }, [anchor, active]);

    useEffect(() => {
        if (rows && active.r >= rows) { setActive({ r: rows - 1, c: active.c }); setAnchor(null); }
    }, [rows, active]);

    const value = useCallback((o, col) => {
        const k = `${o.id}:${col.key}`;
        if (k in drafts) return drafts[k];
        return String(col.get(o) ?? '');
    }, [drafts]);
    const editable = (o, col) => !!col.edit && col.edit(o);

    // Keyboard moves keep the active cell in view inside the sheet (never scrolls the page),
    // clear of the frozen header row and Order column.
    const scrollNext = useRef(false);
    useEffect(() => {
        if (!scrollNext.current) return;
        scrollNext.current = false;
        const g = gridRef.current;
        const el = g?.querySelector(`[data-cell="${r0}:${active.c}"]`);
        if (!g || !el) return;
        const gr = g.getBoundingClientRect();
        const cr = el.getBoundingClientRect();
        const top = gr.top + 32;
        const bottom = gr.top + g.clientHeight;
        if (cr.top < top) g.scrollTop -= top - cr.top;
        else if (cr.bottom > bottom) g.scrollTop += cr.bottom - bottom;
        if (active.c > 0) {
            const left = gr.left + 44 + (widths.invoice || SHEET_COLUMNS[0].w);
            const right = gr.left + g.clientWidth;
            if (cr.left < left) g.scrollLeft -= left - cr.left;
            else if (cr.right > right) g.scrollLeft += cr.right - right;
        }
    }, [r0, active.c, widths]);

    /** Save cell changes [{o, col, before, after}]; ``record`` false when undoing/redoing. */
    const save = useCallback((changes, { record = true, fromUndo = null } = {}) => {
        const real = changes.filter((ch) => ch.after !== ch.before);
        if (!real.length) return;
        const keys = real.map((ch) => `${ch.o.id}:${ch.col.key}`);
        setDrafts((prev) => ({ ...prev, ...Object.fromEntries(real.map((ch, i) => [keys[i], ch.after ?? ''])) }));
        setErrors((prev) => { const n = { ...prev }; keys.forEach((k) => delete n[k]); return n; });
        setBusy((b) => b + 1);
        onSave(real.map((ch) => ({ order_id: ch.o.id, field: ch.col.key, value: ch.after })))
            .then((res) => {
                const failed = {};
                (res?.errors || []).forEach((e) => { failed[`${e.order_id}:${e.field}`] = e.detail || 'Not saved.'; });
                if (Object.keys(failed).length) setErrors((prev) => ({ ...prev, ...failed }));
                else setLastSaved(new Date());
                // Undo / redo only what saved.
                const done = real.filter((ch, i) => !failed[keys[i]]);
                if (!done.length) return;
                if (record) { setUndo((u) => [...u.slice(-99), done]); setRedo([]); }
                if (fromUndo === 'undo') setRedo((r) => [...r, done]);
                if (fromUndo === 'redo') setUndo((u) => [...u, done]);
            })
            .catch((err) => {
                const why = err?.response?.data?.detail || 'Could not save. Check your connection and try again.';
                setErrors((prev) => ({ ...prev, ...Object.fromEntries(keys.map((k) => [k, why])) }));
            })
            .finally(() => {
                setDrafts((prev) => { const n = { ...prev }; keys.forEach((k) => delete n[k]); return n; });
                setBusy((b) => b - 1);
            });
    }, [onSave]);

    const move = (dr, dc, extend = false) => {
        const cur = posRef.current.active;
        const r = Math.max(0, Math.min(rows - 1, Math.min(cur.r, rows - 1) + dr));
        const c = Math.max(0, Math.min(cols.length - 1, cur.c + dc));
        const nextAnchor = extend ? (posRef.current.anchor || cur) : null;
        posRef.current = { active: { r, c }, anchor: nextAnchor };
        setAnchor(nextAnchor);
        scrollNext.current = true;
        setActive({ r, c });
    };

    const focusGrid = () => requestAnimationFrame(() => gridRef.current?.focus({ preventScroll: true }));

    const runAction = (o, col) => {
        const spec = o && actions && col.spec ? col.spec(o, actions) : null;
        if (!spec || spec.disabled || spec.busy) return;
        if (col.typed) { setMarkEdit({ id: o.id, value: '' }); return; }
        spec.run?.();
    };

    const startEdit = (initial) => {
        const o = orders[r0];
        const col = cols[active.c];
        if (!o || !editable(o, col)) return;
        setAnchor(null);
        const next = { value: initial ?? value(o, col) };
        editRef.current = next;
        setEditing(next);
    };

    const commit = (dr = 0, dc = 0) => {
        const open = editRef.current;
        if (!open) return;
        editRef.current = null;
        const o = orders[r0];
        const col = cols[active.c];
        const before = value(o, col);
        const after = col.key === 'notes' ? open.value : open.value.trim();
        setEditing(null);
        if (after !== before) {
            if (!after && NOT_CLEARABLE.has(col.key)) {
                setErrors((prev) => ({ ...prev, [`${o.id}:${col.key}`]: `${col.label} cannot be cleared.` }));
            } else save([{ o, col, before, after }]);
        }
        if (dr || dc) move(dr, dc);
        focusGrid();
    };

    const cellsInRange = () => {
        const out = [];
        for (let r = range.r1; r <= range.r2; r += 1) {
            for (let c = range.c1; c <= range.c2; c += 1) out.push({ o: orders[r], col: cols[c] });
        }
        return out;
    };

    const clearRange = () => {
        const changes = cellsInRange()
            .filter(({ o, col }) => o && editable(o, col) && !NOT_CLEARABLE.has(col.key))
            .map(({ o, col }) => ({ o, col, before: value(o, col), after: '' }));
        save(changes);
    };

    const revertRange = () => {
        const changes = cellsInRange()
            .filter(({ o, col }) => o?.edits?.[col.key])
            .map(({ o, col }) => ({ o, col, before: value(o, col), after: null }));
        save(changes);
    };

    const runUndo = (redoing = false) => {
        const stack = redoing ? redo : undo;
        if (!stack.length) return;
        const batch = stack[stack.length - 1];
        (redoing ? setRedo : setUndo)(stack.slice(0, -1));
        // Both stacks hold batches as they were applied; undoing or redoing one puts each cell back.
        const back = batch.map((ch) => {
            const o = orders.find((x) => x.id === ch.o.id) || ch.o;
            return { o, col: ch.col, before: value(o, ch.col), after: ch.before };
        });
        save(back, { record: false, fromUndo: redoing ? 'redo' : 'undo' });
    };

    const onKeyDown = (e) => {
        if (editing) return; // the cell input handles its own keys
        const mod = e.ctrlKey || e.metaKey;
        const k = e.key;
        if (mod && (k === 'z' || k === 'Z')) { e.preventDefault(); runUndo(e.shiftKey); return; }
        if (mod && (k === 'y' || k === 'Y')) { e.preventDefault(); runUndo(true); return; }
        if (mod && (k === 'a' || k === 'A')) { e.preventDefault(); setAnchor({ r: 0, c: 0 }); setActive({ r: rows - 1, c: cols.length - 1 }); return; }
        const arrows = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
        if (arrows[k]) {
            e.preventDefault();
            const [dr, dc] = arrows[k];
            if (mod) move(dr * rows, dc * cols.length, e.shiftKey);
            else move(dr, dc, e.shiftKey);
            return;
        }
        if (k === 'Tab') { e.preventDefault(); move(0, e.shiftKey ? -1 : 1); return; }
        if (cols[active.c]?.action && (k === 'Enter' || k === ' ')) { e.preventDefault(); runAction(orders[r0], cols[active.c]); return; }
        if (k === 'Enter' || k === 'F2') { e.preventDefault(); startEdit(); return; }
        if (k === 'Delete' || k === 'Backspace') { e.preventDefault(); clearRange(); return; }
        if (k === 'Escape') { setAnchor(null); return; }
        if (k === 'PageDown' || k === 'PageUp') { e.preventDefault(); move(k === 'PageDown' ? 15 : -15, 0, e.shiftKey); return; }
        if (k === 'Home' || k === 'End') { e.preventDefault(); move(0, k === 'Home' ? -cols.length : cols.length, e.shiftKey); return; }
        if (k.length === 1 && !mod && !e.altKey) {
            const o = orders[r0];
            if (o && editable(o, cols[active.c])) { e.preventDefault(); startEdit(k); }
        }
    };

    const onCopy = (e) => {
        if (editing) return;
        const lines = [];
        for (let r = range.r1; r <= range.r2; r += 1) {
            const cells = [];
            for (let c = range.c1; c <= range.c2; c += 1) cells.push(tsvCell(orders[r] ? value(orders[r], cols[c]) : ''));
            lines.push(cells.join('\t'));
        }
        e.clipboardData.setData('text/plain', lines.join('\n'));
        e.preventDefault();
    };

    const onPaste = (e) => {
        if (editing) return;
        const text = e.clipboardData.getData('text/plain');
        if (!text) return;
        e.preventDefault();
        const block = parseTsv(text);
        const changes = [];
        const single = block.length === 1 && block[0].length === 1;
        const multi = range.r2 > range.r1 || range.c2 > range.c1;
        const put = (r, c, v) => {
            const o = orders[r];
            const col = cols[c];
            if (!o || !col || !editable(o, col)) return;
            const after = col.key === 'notes' ? v : v.trim();
            if (!after && NOT_CLEARABLE.has(col.key)) return;
            changes.push({ o, col, before: value(o, col), after });
        };
        if (single && multi) {
            // One copied value fills the whole selection, like Sheets.
            for (let r = range.r1; r <= range.r2; r += 1) for (let c = range.c1; c <= range.c2; c += 1) put(r, c, block[0][0]);
        } else {
            block.forEach((line, i) => line.forEach((v, j) => put(range.r1 + i, range.c1 + j, v)));
            const lastR = Math.min(rows - 1, range.r1 + block.length - 1);
            const lastC = Math.min(cols.length - 1, range.c1 + Math.max(...block.map((l) => l.length)) - 1);
            setAnchor({ r: range.r1, c: range.c1 });
            setActive({ r: lastR, c: lastC });
        }
        save(changes);
    };

    const onCellMouseDown = (e, r, c) => {
        if (e.button !== 0) return;
        if (editRef.current) commit();
        const cur = posRef.current;
        const nextAnchor = e.shiftKey ? (cur.anchor || cur.active) : { r, c };
        posRef.current = { active: { r, c }, anchor: nextAnchor };
        setAnchor(nextAnchor);
        setActive({ r, c });
        dragging.current = true;
        gridRef.current?.focus({ preventScroll: true });
        e.preventDefault();
    };
    const onCellMouseEnter = (r, c) => {
        if (!dragging.current) return;
        posRef.current = { ...posRef.current, active: { r, c } };
        setActive({ r, c });
    };
    useEffect(() => {
        const up = () => { dragging.current = false; };
        window.addEventListener('mouseup', up);
        return () => window.removeEventListener('mouseup', up);
    }, []);

    const startResize = (e, key) => {
        e.preventDefault();
        e.stopPropagation();
        const startX = e.clientX;
        const start = widths[key] || cols.find((c) => c.key === key).w;
        const onMove = (ev) => setWidths((w) => ({ ...w, [key]: Math.max(48, start + ev.clientX - startX) }));
        const onUp = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
            setWidths((w) => { try { localStorage.setItem(WIDTHS_KEY, JSON.stringify(w)); } catch { /* full */ } return w; });
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
    };

    // Column filters: each column's list shows the values left by the OTHER columns' filters, with counts.
    const filterKeys = Object.keys(colFilters || {});
    const getters = useMemo(() => Object.fromEntries(cols.map((c) => [c.key, c.get])), [cols]);
    const filterOptions = (key) => {
        const counts = new Map();
        const place = new Map(); // text -> what it is sorted by
        const sort = cols.find((c) => c.key === key)?.sort;
        (allOrders || orders).forEach((o) => {
            if (!filterKeys.every((k) => k === key || colFilters[k].includes(String(getters[k](o) ?? '')))) return;
            const v = String(getters[key](o) ?? '');
            counts.set(v, (counts.get(v) || 0) + 1);
            if (!place.has(v)) place.set(v, (sort && sort(o)) || v);
        });
        const list = [...counts].map(([value, count]) => ({ value, count }));
        // The order date keeps newest first; other days go by the calendar, everything else sorts naturally, blanks last.
        if (key !== 'date') list.sort((a, b) => (!a.value) - (!b.value) || place.get(a.value).localeCompare(place.get(b.value), undefined, { numeric: true, sensitivity: 'base' }));
        return list;
    };
    const setFilter = (key, next) => {
        if (!onColFilters) return;
        const n = { ...colFilters };
        if (next === undefined) delete n[key]; else n[key] = next;
        onColFilters(n);
    };
    useEffect(() => { setActive((a) => (a.c >= cols.length ? { ...a, c: cols.length - 1 } : a)); }, [cols.length]);

    const activeOrder = orders[r0];
    const activeCol = cols[active.c];
    const activeKey = activeOrder ? `${activeOrder.id}:${activeCol.key}` : '';
    const activeEdit = activeOrder?.edits?.[activeCol.key];
    const errorCount = Object.keys(errors).length;
    const rangeHasEdits = cellsInRange().some(({ o, col }) => o?.edits?.[col.key]);
    const nameBox = `${activeCol.label} · ${activeOrder ? (activeOrder.invoice_number || rowOffset + r0 + 1) : ''}`;
    const barValue = editing ? editing.value : activeOrder ? value(activeOrder, activeCol) : '';

    return (
        <div className="min-w-0">
            {/* Formula bar: which cell, its full value, and the save state. */}
            <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 px-3 py-2 text-xs dark:border-slate-800">
                <span className="w-44 shrink-0 truncate rounded-md bg-slate-100 px-2 py-1 font-medium text-slate-600 dark:bg-slate-800 dark:text-slate-300" title={nameBox}>{nameBox}</span>
                <span className="min-w-0 flex-1 truncate px-1 text-slate-700 dark:text-slate-200" title={barValue}>
                    {barValue || <span className="text-slate-400">{activeOrder && !editable(activeOrder, activeCol) ? (activeCol.why || 'From the marketplace (read-only)') : ''}</span>}
                </span>
                {activeEdit && (
                    <span className="shrink-0 text-amber-600 dark:text-amber-400" title="What the marketplace sent">
                        Marketplace: {activeEdit.was || '(blank)'}
                    </span>
                )}
                <div className="flex shrink-0 items-center gap-1">
                    <button type="button" onClick={() => { runUndo(false); focusGrid(); }} disabled={!undo.length} title="Undo (Ctrl+Z)" aria-label="Undo"
                        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-slate-600 hover:bg-slate-100 disabled:opacity-30 dark:text-slate-300 dark:hover:bg-slate-800">
                        <Undo2 className="h-4 w-4" />
                    </button>
                    <button type="button" onClick={() => { runUndo(true); focusGrid(); }} disabled={!redo.length} title="Redo (Ctrl+Y)" aria-label="Redo"
                        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-slate-600 hover:bg-slate-100 disabled:opacity-30 dark:text-slate-300 dark:hover:bg-slate-800">
                        <Redo2 className="h-4 w-4" />
                    </button>
                    <button type="button" onClick={() => { revertRange(); focusGrid(); }} disabled={!rangeHasEdits}
                        title="Put the selected cells back to what the marketplace sent"
                        className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-slate-600 hover:bg-slate-100 disabled:opacity-30 dark:text-slate-300 dark:hover:bg-slate-800">
                        <RotateCcw className="h-3.5 w-3.5" /> Revert
                    </button>
                </div>
                {filterKeys.length > 0 && (
                    <button type="button" onClick={() => onColFilters?.({})} title="Show every row again"
                        className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md bg-accent-50 px-2 font-medium text-accent-700 hover:bg-accent-100 dark:bg-accent-900/40 dark:text-accent-300 dark:hover:bg-accent-900/60">
                        <Filter className="h-3.5 w-3.5" /> {filterKeys.length} filter{filterKeys.length === 1 ? '' : 's'} on <X className="h-3.5 w-3.5" aria-label="Clear all filters" />
                    </button>
                )}
                <span className="shrink-0 text-slate-500 dark:text-slate-400" aria-live="polite">
                    {busy > 0 ? (
                        <span className="inline-flex items-center gap-1"><Loader2 className="h-3.5 w-3.5 animate-spin" /> Saving…</span>
                    ) : errorCount ? (
                        <span className="inline-flex items-center gap-1 text-rose-600 dark:text-rose-400" title={Object.values(errors).join('\n')}>
                            <AlertCircle className="h-3.5 w-3.5" /> {errorCount} cell{errorCount === 1 ? '' : 's'} not saved
                        </span>
                    ) : lastSaved ? (
                        <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400"><CheckCircle2 className="h-3.5 w-3.5" /> All changes saved</span>
                    ) : 'Type or paste to edit'}
                </span>
            </div>

            <div
                ref={gridRef}
                role="grid"
                aria-label="Orders sheet"
                aria-rowcount={rows + 1}
                tabIndex={0}
                onKeyDown={onKeyDown}
                onCopy={onCopy}
                onPaste={onPaste}
                className="relative max-h-[calc(100dvh-16rem)] min-h-64 overflow-auto outline-none select-none"
            >
                <table className="table-fixed border-separate border-spacing-0 text-xs" style={{ width: 44 + cols.reduce((sum, c) => sum + (widths[c.key] || c.w), 0) }}>
                    <colgroup>
                        <col style={{ width: 44 }} />
                        {cols.map((c) => <col key={c.key} style={{ width: widths[c.key] || c.w }} />)}
                    </colgroup>
                    <thead>
                        <tr>
                            <th className="sticky top-0 left-0 z-30 h-8 border-r border-b border-slate-200 bg-slate-100 dark:border-slate-700 dark:bg-slate-800" />
                            {cols.map((c, ci) => (
                                <th
                                    key={c.key}
                                    scope="col"
                                    className={`sticky top-0 z-20 h-8 border-r border-b border-slate-200 px-2 text-left font-semibold whitespace-nowrap dark:border-slate-700 ${
                                        ci >= range.c1 && ci <= range.c2 ? 'bg-accent-100 text-accent-800 dark:bg-accent-900/50 dark:text-accent-200' : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                                    } ${ci === 0 ? 'z-30' : ''}`}
                                    style={ci === 0 ? { left: 44 } : undefined}
                                >
                                    <span className="flex items-center gap-1">
                                        <span className="min-w-0 flex-1 truncate">
                                            {c.label}
                                            {!c.edit && !c.action && <span className="ml-1 text-[10px] font-normal text-slate-400" title={c.why || 'From the marketplace (read-only)'}>🔒</span>}
                                        </span>
                                        {!c.action && onColFilters && (
                                            <button
                                                type="button"
                                                aria-label={`Filter ${c.label}`}
                                                aria-pressed={!!colFilters[c.key]}
                                                title={colFilters[c.key] ? `Filtered: ${colFilters[c.key].length} value${colFilters[c.key].length === 1 ? '' : 's'}` : `Filter ${c.label}`}
                                                onMouseDown={(e) => e.stopPropagation()}
                                                onClick={(e) => {
                                                    const rect = e.currentTarget.getBoundingClientRect();
                                                    setFilterOpen((f) => (f?.key === c.key ? null : { key: c.key, rect: { left: rect.left, bottom: rect.bottom } }));
                                                }}
                                                className={`mr-1 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded ${
                                                    colFilters[c.key]
                                                        ? 'bg-accent-600 text-white'
                                                        : 'text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-700 dark:hover:text-slate-200'
                                                }`}
                                            >
                                                <Filter className="h-3 w-3" />
                                            </button>
                                        )}
                                    </span>
                                    <span
                                        role="separator"
                                        aria-orientation="vertical"
                                        title="Drag to resize"
                                        onMouseDown={(e) => startResize(e, c.key)}
                                        className="absolute top-0 right-0 h-full w-1.5 cursor-col-resize hover:bg-accent-400/60"
                                    />
                                </th>
                            ))}
                        </tr>
                    </thead>
                    <tbody>
                        {rows === 0 && (
                            <tr>
                                <td colSpan={cols.length + 1} className="px-4 py-8 text-center text-sm text-slate-500 dark:text-slate-400">
                                    No orders match these filters.
                                    {filterKeys.length > 0 && (
                                        <button type="button" onClick={() => onColFilters?.({})} className="ml-2 font-medium text-accent-600 hover:underline dark:text-accent-400">Clear filters</button>
                                    )}
                                </td>
                            </tr>
                        )}
                        {orders.map((o, r) => {
                            const rowOn = r >= range.r1 && r <= range.r2;
                            return (
                                <tr key={o.id}>
                                    <th
                                        scope="row"
                                        className={`sticky left-0 z-10 h-8 border-r border-b border-slate-200 px-1 text-center font-normal tabular-nums dark:border-slate-700 ${
                                            rowOn ? 'bg-accent-100 text-accent-800 dark:bg-accent-900/50 dark:text-accent-200' : 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400'
                                        }`}
                                    >
                                        {rowOffset + r + 1}
                                    </th>
                                    {cols.map((col, c) => {
                                        const key = `${o.id}:${col.key}`;
                                        const isActive = r === r0 && c === active.c;
                                        const inRange = rowOn && c >= range.c1 && c <= range.c2;
                                        const canEdit = editable(o, col);
                                        const edited = o.edits?.[col.key];
                                        const err = errors[key];
                                        const saving = key in drafts;
                                        const v = value(o, col);
                                        const tip = err || (edited ? `Changed by you · marketplace: ${edited.was || '(blank)'}` : v);
                                        return (
                                            <td
                                                key={col.key}
                                                data-cell={`${r}:${c}`}
                                                role="gridcell"
                                                aria-selected={inRange}
                                                aria-readonly={!canEdit}
                                                title={col.action ? '' : tip}
                                                onMouseDown={(e) => onCellMouseDown(e, r, c)}
                                                onMouseEnter={() => onCellMouseEnter(r, c)}
                                                onDoubleClick={() => startEdit()}
                                                className={`relative h-8 border-r border-b border-slate-100 dark:border-slate-800 ${col.action ? 'px-1.5 text-center' : 'px-2'} ${
                                                    c === 0 ? 'sticky z-10 font-medium' : ''
                                                } ${
                                                    err ? 'bg-rose-50 dark:bg-rose-950'
                                                        : inRange && !isActive ? 'bg-accent-50 dark:bg-slate-800'
                                                            : canEdit || col.action ? 'bg-white dark:bg-slate-900' : 'bg-slate-50 text-slate-500 dark:bg-slate-950 dark:text-slate-400'
                                                } ${col.align === 'right' ? 'text-right tabular-nums' : ''} ${saving ? 'text-slate-400' : ''}`}
                                                style={c === 0 ? { left: 44 } : undefined}
                                            >
                                                {isActive && editing ? (
                                                    <input
                                                        autoFocus
                                                        aria-label={`${col.label} of ${o.invoice_number || 'order'}`}
                                                        value={editing.value}
                                                        onChange={(e) => { const next = { value: e.target.value }; editRef.current = next; setEditing(next); }}
                                                        onFocus={(e) => { const n = e.target.value.length; e.target.setSelectionRange(n, n); }}
                                                        onBlur={() => commit()}
                                                        onKeyDown={(e) => {
                                                            e.stopPropagation();
                                                            if (e.key === 'Enter') { e.preventDefault(); commit(e.shiftKey ? -1 : 1, 0); }
                                                            else if (e.key === 'Tab') { e.preventDefault(); commit(0, e.shiftKey ? -1 : 1); }
                                                            else if (e.key === 'Escape') { e.preventDefault(); editRef.current = null; setEditing(null); focusGrid(); }
                                                        }}
                                                        className="absolute inset-0 z-20 h-full w-full min-w-full border-2 border-accent-500 bg-white px-1.5 text-xs text-slate-900 outline-none select-text dark:bg-slate-800 dark:text-slate-100"
                                                    />
                                                ) : col.action ? (
                                                    (() => {
                                                        const spec = actions ? col.spec(o, actions) : null;
                                                        if (col.typed && markEdit?.id === o.id) {
                                                            return (
                                                                <input
                                                                    autoFocus
                                                                    aria-label={`Vendor order number for ${o.invoice_number || 'order'}`}
                                                                    placeholder="Vendor order no."
                                                                    value={markEdit.value}
                                                                    onChange={(e) => setMarkEdit({ id: o.id, value: e.target.value })}
                                                                    onBlur={() => setMarkEdit(null)}
                                                                    onKeyDown={(e) => {
                                                                        e.stopPropagation();
                                                                        if (e.key === 'Escape') { e.preventDefault(); setMarkEdit(null); focusGrid(); }
                                                                        if (e.key === 'Enter' && markEdit.value.trim()) {
                                                                            e.preventDefault();
                                                                            Promise.resolve(actions.markPurchased(o, markEdit.value.trim())).then((ok) => { if (ok !== false) { setMarkEdit(null); focusGrid(); } });
                                                                        }
                                                                    }}
                                                                    className="absolute inset-0 z-20 h-full w-full min-w-full border-2 border-emerald-500 bg-white px-1.5 text-xs text-slate-900 outline-none select-text dark:bg-slate-800 dark:text-slate-100"
                                                                />
                                                            );
                                                        }
                                                        if (!spec) return null;
                                                        if (col.tick) {
                                                            return (
                                                                <input
                                                                    type="checkbox"
                                                                    tabIndex={-1}
                                                                    checked={!!spec.checked}
                                                                    disabled={spec.busy}
                                                                    title={spec.title}
                                                                    aria-label={`Uploaded to the marketplace: ${o.invoice_number || 'order'}`}
                                                                    onChange={() => spec.run()}
                                                                    className="h-3.5 w-3.5 accent-emerald-600"
                                                                />
                                                            );
                                                        }
                                                        return <ActionButton spec={spec} onRun={() => runAction(o, col)} />;
                                                    })()
                                                ) : col.links && v ? (
                                                    <span className="flex items-center gap-1">
                                                        <span className="min-w-0 flex-1 truncate">{v}</span>
                                                        {col.links(o).slice(0, 3).map((s) => (
                                                            <a
                                                                key={s.url}
                                                                href={s.url}
                                                                target="_blank"
                                                                rel="noreferrer"
                                                                tabIndex={-1}
                                                                title={`Open ${s.text}`}
                                                                aria-label={`Open ${s.text}`}
                                                                onMouseDown={(e) => e.stopPropagation()}
                                                                className="shrink-0 text-accent-600 dark:text-accent-400"
                                                            >
                                                                <ExternalLink className="h-3.5 w-3.5" />
                                                            </a>
                                                        ))}
                                                    </span>
                                                ) : (
                                                    <span className="block truncate">{v}</span>
                                                )}
                                                {edited && !err && (
                                                    <span aria-hidden="true" className="pointer-events-none absolute top-0 right-0 h-0 w-0 border-t-[7px] border-l-[7px] border-t-amber-500 border-l-transparent" />
                                                )}
                                                {err && (
                                                    <span aria-hidden="true" className="pointer-events-none absolute top-0 right-0 h-0 w-0 border-t-[7px] border-l-[7px] border-t-rose-500 border-l-transparent" />
                                                )}
                                                {isActive && !editing && (
                                                    <span aria-hidden="true" className="pointer-events-none absolute -inset-px z-10 border-2 border-accent-500" />
                                                )}
                                            </td>
                                        );
                                    })}
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>
            {filterOpen && cols.find((c) => c.key === filterOpen.key) && (
                <ColumnFilter
                    col={cols.find((c) => c.key === filterOpen.key)}
                    anchor={filterOpen.rect}
                    options={filterOptions(filterOpen.key)}
                    selected={colFilters[filterOpen.key]}
                    onChange={(next) => setFilter(filterOpen.key, next)}
                    onClose={() => setFilterOpen(null)}
                />
            )}
            <p className="border-t border-slate-100 px-3 py-1.5 text-[11px] text-slate-500 dark:border-slate-800 dark:text-slate-400">
                Double-click or start typing to edit · Enter or Tab saves · Ctrl+C / Ctrl+V copy and paste with Excel or Google Sheets · Delete clears · Ctrl+Z undo · funnel on a heading filters its column · buttons after Notes run the order actions ·
                <span className="mx-1 inline-block h-0 w-0 border-t-[6px] border-l-[6px] border-t-amber-500 border-l-transparent align-top" />changed by you (kept when orders are fetched again) · grey cells are read-only
                {activeKey && errors[activeKey] && <span className="ml-2 text-rose-600 dark:text-rose-400">· {errors[activeKey]}</span>}
            </p>
        </div>
    );
}
